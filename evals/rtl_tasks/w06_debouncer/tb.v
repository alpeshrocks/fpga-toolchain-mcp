`timescale 1ns / 1ps
module hidden_tb;
    reg     clk = 1'b0;
    reg     rst = 1'b1;
    reg     din = 1'b0;
    wire    dout;
    integer errors = 0;

    debouncer #(.STABLE(4)) dut (.clk(clk), .rst(rst), .din(din), .dout(dout));

    always #5 clk = ~clk;

    task drive(input value, input integer cycles);
        begin
            din = value;
            repeat (cycles) @(posedge clk);
            #1;
        end
    endtask

    task expect_out(input value, input [255:0] what);
        begin
            if (dout !== value) begin
                $display("FAIL: %0s: dout=%b expected=%b at t=%0t", what, dout, value, $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        expect_out(1'b0, "after reset");
        drive(1'b1, 3);
        expect_out(1'b0, "three high cycles are not enough");
        drive(1'b0, 1);
        drive(1'b1, 3);
        expect_out(1'b0, "a glitch restarts the count");
        drive(1'b1, 1);
        expect_out(1'b1, "four stable high cycles");
        drive(1'b0, 2);
        drive(1'b1, 1);
        drive(1'b0, 3);
        expect_out(1'b1, "bounce on release is ignored");
        drive(1'b0, 1);
        expect_out(1'b0, "four stable low cycles");
        drive(1'b1, 10);
        expect_out(1'b1, "long press");
        if (errors == 0) $display("PASS: debouncer");
        $finish;
    end
endmodule
