`timescale 1ns / 1ps
module hidden_tb;
    reg  [7:0] req;
    wire [2:0] index;
    wire       valid;
    integer    errors = 0;
    integer    i;
    integer    k;
    reg  [2:0] expected;

    priority_encoder dut (.req(req), .index(index), .valid(valid));

    initial begin
        for (i = 0; i < 256; i = i + 1) begin
            req = i[7:0];
            #1;
            expected = 3'd0;
            for (k = 0; k < 8; k = k + 1)
                if (req[k]) expected = k[2:0];
            if (valid !== (req != 8'd0)) begin
                $display("FAIL: req=%b valid=%b at t=%0t", req, valid, $time);
                errors = errors + 1;
            end
            if (index !== expected) begin
                $display("FAIL: req=%b index=%0d expected=%0d at t=%0t", req, index, expected, $time);
                errors = errors + 1;
            end
        end
        if (errors == 0) $display("PASS: priority_encoder");
        $finish;
    end
endmodule
