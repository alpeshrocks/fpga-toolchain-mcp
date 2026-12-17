`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg  [7:0] duty = 8'd0;
    wire       out;
    integer    errors = 0;
    integer    i;
    integer    high;
    integer    falls;
    reg        previous;

    pwm dut (.clk(clk), .rst(rst), .duty(duty), .out(out));

    always #5 clk = ~clk;

    task measure(input [7:0] value);
        begin
            rst = 1'b1;
            duty = value;
            @(posedge clk);
            #1 rst = 1'b0;
            high = 0;
            falls = 0;
            previous = out;
            for (i = 0; i < 256; i = i + 1) begin
                #1;
                if (out === 1'b1) high = high + 1;
                if (previous === 1'b1 && out === 1'b0) falls = falls + 1;
                previous = out;
                @(posedge clk);
                #1;
            end
            if (high != value) begin
                $display("FAIL: duty=%0d gave %0d high cycles in a period at t=%0t", value, high, $time);
                errors = errors + 1;
            end
            if (value != 0 && value != 255 && falls != 1) begin
                $display("FAIL: duty=%0d output fell %0d times in a period at t=%0t", value, falls, $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        measure(8'd0);
        measure(8'd1);
        measure(8'd64);
        measure(8'd128);
        measure(8'd200);
        measure(8'd255);
        if (errors == 0) $display("PASS: pwm");
        $finish;
    end
endmodule
