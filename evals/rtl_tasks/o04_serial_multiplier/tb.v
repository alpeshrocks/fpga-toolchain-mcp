`timescale 1ns / 1ps
module hidden_tb;
    reg         clk = 1'b0;
    reg         rst = 1'b1;
    reg         start = 1'b0;
    reg  [7:0]  a = 8'd0;
    reg  [7:0]  b = 8'd0;
    wire [15:0] product;
    wire        done;
    integer     errors = 0;
    integer     i;
    integer     waited;
    reg  [31:0] state = 32'hC0FF_EE11;

    multiplier dut (
        .clk(clk), .rst(rst), .start(start), .a(a), .b(b), .product(product), .done(done)
    );

    always #5 clk = ~clk;

    task multiply(input [7:0] x, input [7:0] y);
        begin
            a = x;
            b = y;
            start = 1'b1;
            @(posedge clk);
            #1 start = 1'b0;
            // The operands are only guaranteed during the start cycle.
            a = ~x;
            b = ~y;
            waited = 1;
            while (done !== 1'b1 && waited <= 16) begin
                @(posedge clk);
                #1 waited = waited + 1;
            end
            if (done !== 1'b1) begin
                $display("FAIL: %0d * %0d: no done within 16 cycles at t=%0t", x, y, $time);
                errors = errors + 1;
            end else if (product !== x * y) begin
                $display("FAIL: %0d * %0d = %0d, expected %0d at t=%0t", x, y, product, x * y, $time);
                errors = errors + 1;
            end
            @(posedge clk);
            #1;
            if (done !== 1'b0) begin
                $display("FAIL: done longer than one cycle at t=%0t", $time);
                errors = errors + 1;
            end
            if (product !== x * y) begin
                $display("FAIL: product did not hold after done at t=%0t", $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        multiply(8'd0, 8'd0);
        multiply(8'd1, 8'd255);
        multiply(8'd255, 8'd255);
        multiply(8'd128, 8'd2);
        multiply(8'd13, 8'd17);
        for (i = 0; i < 40; i = i + 1) begin
            state = state ^ (state << 13);
            state = state ^ (state >> 17);
            state = state ^ (state << 5);
            multiply(state[7:0], state[15:8]);
        end
        if (errors == 0) $display("PASS: multiplier");
        $finish;
    end
endmodule
